# Engineering decisions

## 2026-12-29 — Deployment and rollback decisions

- **A release is compatible only when the database is at exactly the Alembic head of its image**, read from the image itself. Additive migrations do not help: the image's start command runs `alembic upgrade head`, which fails on an unknown revision.
- **Automatic rollback only without a schema change.** After a migration the script stops, leaves the new release running and prints the backups. It never downgrades or restores: that would silently discard writes.
- **A rolled-back deployment still fails** (exit 20), so CI never reports it as deployed.
- **A rollback uses the Compose file the release was deployed with** (`.deploy/releases/<tag>.compose.yml`): networks changed between releases before. `.env` is not versioned.
- **The recovery advice leaves out the backup made before the current release was installed:** it can be an empty database. Retention still keeps it.
- **The smoke test is repeated, the sign-in check is not:** five wrong passwords lock the account.
- **Application logs of a failed release go to a private file,** not to the console, because CI keeps console output.

## 2026-12-28 — Outbound proxy decisions

- **Each SDK client gets the proxy explicitly**, not through process-wide `HTTPS_PROXY`. Gemini is the exception: its SDK speaks gRPC without a proxy option, so `gemini_sdk` sets `grpc_proxy`, which only gRPC reads.
- **DNS:** behind the proxy, a failed local lookup is accepted and Squid decides on the address. A lookup that succeeds locally must still be public. Without a proxy nothing changed (resolve, check, pin).
- **Squid must refuse every range `_is_safe_ip` refuses.** `test_deploy_ready.py` compares the two.
- **Preflight fails only when no LLM provider can answer.** One working provider, or only throttled ones, gives warnings. Tavily is optional and is contacted without its key, because Tavily documents no free endpoint that checks one.
- **`ingest-worker` keeps no outbound route** (it parses untrusted files).

## 2026-12-09 — Embedding remediation decisions

- **Keep both models and their pinned revisions** (BGE-M3 `5617a9f6…`, MiniLM `1110a243…`); no re-embedding. Option A of the audit.
- **ONNX FP32 is accepted, but not the default.**
  - It is accepted only for profiles with measured parity (vector cosine ≥ 0.9999998, top-10 overlap 1.0 incl. ONNX queries against stored PyTorch documents). Runtime is a deployment choice, not part of the vector key.
  - Default stays PyTorch: ONNX is 3.6–4.3× faster for queries but not for documents, and uses about 0.5 GB more for BGE-M3.
  - No INT8.
- **Thresholds unchanged.** The calibrated, reranked score at 0.60 rejects all out-of-domain eval cases for both profiles; per-profile overrides exist for SME-backed changes only.
- **Dense backend:** `memory` stays the default; `pgvector_hnsw` is offered for memory-bound deployments. SQL filters never replace the in-memory access mask.
- **Guard changes only add removals.** A registry table presented as a transaction is always critical; an instruction's purpose verb must appear in the evidence for that identifier. Strict object matching is kept.
- **Dedicated embedding service deferred** until more than one API replica, more than about 10 QPS sustained, or memory requires it.

## 2026-11-26 — Document ingestion runs through a persistent PostgreSQL queue

Context: the owner asked for Super Admin uploads of any number of folders and documents, with "Process all documents" running a managed queue. It needs workload balancing, page segmentation of large documents, controlled concurrency, retries, live progress, checkpoint resume, duplicate detection, fault isolation and a queue that survives restarts. The chatbot must stay available throughout, and the owner asked for Pause/Resume. They asked for a "production-grade, scalable architecture" and left the how to Claude.

Decision:
- **Queue in PostgreSQL, not Redis or Celery.** Migration `0021_ingestion_queue` adds `ingestion_jobs`, `ingestion_tasks`, `ingestion_staged_chunks`, `ingestion_workers` and `documents.source_path` (additive only).
  - Workers claim tasks with `FOR UPDATE SKIP LOCKED` and hold a renewable lease (`INGESTION_LEASE_SECONDS`). An expired lease is taken over, and after `max_attempts` takeovers the task fails with `WORKER_LOST`.
  - A partial unique index allows one open task per document.
  - Reason: the queue state lives next to the data it changes, so there is no new service, no dual-write problem, and multiple workers scale horizontally. Redis exists in production but holds only rate limits.
- **Ownership.** Every executor write commits only after `lock_owned` (row lock, owner check and lease extension in the same transaction). A background lease keeper renews the lease during long steps. Job-level operations lock the job row. Shutdown returns held tasks without using an attempt, and tasks orphaned in cancelled or paused jobs are reaped when the next task is claimed.
- **Worker placement.** `INGESTION_WORKER_MODE`:
  - `embedded` (the development default; started in the API lifespan);
  - `external` (production: the `ingest-worker` compose service, `python -m backend.app.ingestion.worker`; the API only enqueues);
  - `off` (tests).
- **Segments and checkpoints.** PDFs are read `INGESTION_SEGMENT_PAGES` pages at a time from the file (`extract_pdf_pages`), and each segment's chunks are committed together with the task checkpoint. Other formats are one segment. Chunking, metadata, embeddings and the count verification are unchanged from the old pipeline.
- **Staging and atomic promotion.** Chunks go to `ingestion_staged_chunks`, which retrieval never reads. In one transaction, promotion deletes the document's old chunks, inserts the staged ones (`INSERT ... SELECT`), adds candidate-profile vectors (computed beforehand) and verifies the count. Effect: no half-indexed document is ever searchable, and a re-processed document stays answerable in its old version until the new one is ready.
- **Final failure keeps the old semantics:** the document's chunks are removed, `status=failed`, `error_message=DOCUMENT_PROCESSING_FAILED`. `ingestion_tasks.error_code` holds a generic code (`NO_READABLE_TEXT`, `FILE_MISSING`, `EXTRACTION_FAILED`, `PAGE_LIMIT_EXCEEDED`, `PROCESSING_ERROR`, `OUT_OF_MEMORY`, `WORKER_LOST`, `DOCUMENT_DELETED`). Permanent errors fail at once; others are retried with exponential backoff (`INGESTION_RETRY_BASE_SECONDS` x 2^n).
- **Balancing.** There are `INGESTION_MAX_CONCURRENCY` slots per worker. One heavy slot runs the oldest task whose estimated cost (size, pages, OCR) is at least `INGESTION_HEAVY_TASK_COST`; the other slots run light tasks cheapest first. Embedding calls are serialised per process.
  - Resource guard: below `INGESTION_MIN_FREE_MEMORY_MB` (cgroup, `/proc/meminfo` or Windows) or above `INGESTION_MAX_CPU_LOAD` per core, only slot 0 continues, so progress never stops.
  - In embedded mode, segments wait up to `INGESTION_YIELD_MAX_SECONDS` while chat answers are running.
- **Chat availability.** The retrieval cache rebuilds without blocking queries:
  - the index is built outside `_cache_lock` behind a single-flight `_build_lock`;
  - the corpus signature is (chunk count, max `insertion_order`), so out-of-process replacements are detected;
  - a signature change serves the current index and schedules a background rebuild (`schedule_index_refresh`, at most every `INGESTION_INDEX_REFRESH_SECONDS`);
  - `invalidate_cache()` (deletion, access groups, tier) still drops the index at once, and a rebuild that started before an invalidation is not installed (generation counter).
- **Pause / Resume / Cancel** are job states. Pause stops new claims, and running tasks stop at their next segment boundary and return to the queue with their checkpoint, without using an attempt. Cancel discards staged chunks, and each document returns to its pre-run status.
- **Uploads.** The browser walks folders, keeps relative paths and sends batches of up to `UPLOAD_MAX_FILES_PER_REQUEST` files / `MAX_TOTAL_UPLOAD_BYTES` (from `GET /documents/upload-config`).
  - The server sanitises the folder (`safe_relative_folder`), writes via a `.part` file and `os.replace`, and stores `source_path`.
  - Exact-content duplicates (SHA-256) are reported and not stored. A failed duplicate is set back to pending.
  - The disk scan registers nested files with their relative path, skips content duplicates, and repairs pre-0021 rows whose file sits in a subfolder.

Consequences:
- `start_processing` returns `started` / `extended` / `resumed` / `already_running`, with `job_id` and `queued`. Process All while a job is running adds new documents to it.
- `_execute_pipeline` (scripts and tests) now runs the same queue inline in a dedicated job.
- The in-memory `_process_worker` is gone.
- New documents appear in chat up to the refresh interval plus rebuild time after they complete (in external mode, after the 30 s cache validation interval).
- Rollback: revert the code; the migration's downgrade drops the new tables and the column. Documents registered in subfolders would then be unreadable by the old pipeline.

## 2026-11-25 — Question scope: SAP BRIM, checked every way before declining

Context: the owner asked that every question connected to SAP BRIM be answered, that every way a question could be BRIM be checked first, and that only a question with no SAP BRIM connection be rejected. A question that continues the chat's BRIM topic must also be answered. Asked about standalone SAP questions (MM, SD, FI, ABAP), the owner chose **answer them from the BRIM angle**.

Decision:
- The intent analysis (`intent_analyzer._SYSTEM`) runs four checks before judging scope:
  1. BRIM itself, including generic billing, invoicing, charging, dunning and subscription questions without the word SAP;
  2. a continuation of the chat's BRIM topic;
  3. a connected SAP area (MM, SD, FI/CO, GL, Business Partner, ABAP, Basis, Fiori, BTP, "what is SAP"), which becomes `brim_integration`;
  4. the BRIM profession (learning, certification, careers, projects).
- Ambiguous BRIM-or-other-SAP wording takes the BRIM reading; the model does not ask.
- `other_sap` (declined) means an SAP area with no BRIM link: HR payroll, SuccessFactors recruiting, PP, QM, PM, EWM.
- `parse_analysis`: scope `brim` or `brim_integration` sets `about_sap` true even when the model chose category `general`. In the live baseline the model filed MM/SD questions under `general`. Small talk still wins.
- Answer prompts (`BRIM_SCOPE_RULE`, now also appended to `SPRINT_SYSTEM_PROMPT`):
  - answer a connected SAP area briefly, then explain how it connects to BRIM;
  - decline only areas with no BRIM link.
- Rule-based fallback (model unavailable):
  - `brim_scope.is_outside_brim` declines only `NO_BRIM_LINK_SAP_TERMS`, and only when the question has no BRIM term and no `BRIM_LINKED_SAP_TERMS` term;
  - `sap_classifier` accepts strong BRIM terms and "dunning" without the word SAP.
- `NON_BRIM_SAP_TERMS` is unchanged; the knowledge-base audit still uses it.
- `.env`: `BRIM_ONLY_SCOPE` False → True. With False, every SAP question was accepted and the answer prompts had no BRIM rule.

Consequence: more questions are answered (and billed). MM/SD/FI/ABAP answers are framed for BRIM. Rollback: set `BRIM_ONLY_SCOPE=False` (SAP-wide), or revert the prompt and fallback changes.

## 2026-11-24 — BRIM knowledge folders: filing is content-first, asynchronous and never in the request path

Context: the owner asked for eight BRIM folders that fill themselves from uploaded documents, with stored data and coverage per folder. The owner's Phase 1 conditions (spec §10):
- content first, filename supporting only;
- no change to RAG;
- staleness from content identity;
- isolation from ingestion;
- no classification inside GET;
- honest coverage wording.

Decision:
- **Classifier:**
  - deterministic, reusing the corpus module rules read-only;
  - only BRIM-specific strong matches count (no bare abbreviations, no generic SAP/business terms);
  - the filename breaks exact ties only;
  - mixed documents go to Cross-Module.
- **Filing:** done by an in-process background worker that the processing pipeline only enqueues to. Each attempt has its own transaction and a per-document advisory lock.
- **Staleness:** a row is current while `file_hash`, status, chunk count + insertion-order range and both versions match.
- **Coverage:** shown as "Preliminary Topic Coverage — keyword evidence, not verified knowledge", with four levels.

Alternatives:
- Writing a module into chunk `metadata_json`: rejected, because it touches RAG data.
- Classifying synchronously in the pipeline or in GET: rejected; it can fail ingestion or slow reads.
- Chunk count as staleness: rejected by the owner; same-count content changes would be missed.
- LLM classification: cost, non-determinism.

Consequences:
- The worker is per process. With several uvicorn workers, the "Reclassify all" exclusivity and the queue counts are per process (KNOWN_ISSUES BRIM-001).
- Phase 2 (`PHASE2_PLAN.md`) adds an official taxonomy, chunk-level and verified evidence without changing these tables.

## 2026-11-02 — Scholar publishes grounding-rejected answers with a notice; web search is the last fallback

Context: Scholar answered "What are the types in SAP BRIM?" with "I couldn't generate a verified response right now." The audit trail showed every provider tier had responded. The claim verifier rejected the generated answer, and the pipeline (audit F-03, "unverified drafts are never shown") replaced it with the generic message. Web search was not retried because it had already run. The owner asked for a meaningful answer instead of a generic error, without ever claiming an answer is verified when it is not, and for web search as the final fallback after the three LLM tiers.

Decision: an answer that still fails the grounding gate after repair (and after the web retry, which now also adopts an equally ranked web-backed candidate) is published with `verification_status` `partial`/`unverified`, never `verified`. Before publication:
- sentences with contradicted or critical claims, or with SAP identifiers the verifier classed as unconfirmed (`critical_unsupported_claims`), are removed by `apply_guard`;
- a visible note is appended, plus up to three approved SAP web links when web evidence was used.

When no LLM tier answers, approved SAP web results (already fetched in the request, else a new Tavily search when `WEB_FALLBACK_ENABLED`) become a structured, linked answer marked unverified. Only when that also fails does the user see `ALL_METHODS_UNAVAILABLE_RESPONSE`.

Alternatives: keep failing closed (the reported bug); lower `ANSWER_GROUNDING_THRESHOLD` or relax the identifier rule (silently publishes weaker answers as "verified"); fall back to an ungrounded Sprint-style answer (discards retrieved evidence).

Reasoning: the gate stays unchanged and still decides `verified`. What changed is that a rejected answer is labelled rather than discarded, and the unsafe parts are still removed.

Consequences: F-03's "never shown" guarantee no longer holds for Scholar. The guarantees are now: unverified text is never streamed before verification finishes, and it is never labelled verified. Regular users see the in-text note. `verification_status` is still exposed to them only when it is `unavailable`. Web links appear in the answer text for web-fallback and web-backed unverified answers; knowledge-base citations stay admin-only. Landing and How-it-works copy updated. Relevant files: `services/rag_service.py` (`_publish_unverified`, `_final_web_search`, `_web_fallback_result`), `services/llm_service.py`, `tests/test_llm_web_fallback_chain.py`.

## 2026-10-27 — Comparisons require grounded RAG

Context: the router's simple-definition patterns treated “difference between” SAP component questions as direct LLM answers.

Decision: route comparisons through `COMPLEX_SAP` retrieval/grounding.

Alternatives: retain direct response for speed; special-case a small set of static comparisons.

Reasoning: relationships between BRIM components are more than an acronym definition and can require product/process evidence. The change is narrow and preserves direct routing for true definitions.

Consequences: comparison questions may take longer and depend on available evidence; they gain the normal RAG safeguards. Relevant files: `services/query_router.py`, `tests/test_query_router.py`.

## 2026-10-27 — Streaming RAG uses the same supplied-chat ownership contract

Context: synchronous `/rag/query` returned 404 for an inaccessible chat ID, while the streaming endpoint did not.

Decision: reject inaccessible supplied IDs before opening the streaming flow.

Consequence: callers now receive a consistent 404 instead of an unscoped generation. Relevant file: `api/rag.py`.

## 2026-10-27 — Summarize only rows outside the recent 20, with a per-chat watermark

Context: the former updater appended only the latest exchange and could not identify older rows that had left the immediate context window.

Decision: select out-of-window rows in `(created_at, id)` order, serialize updates with a chat-row lock, and commit bounded sanitized excerpts together with a timestamp/id watermark.

Alternatives: keep appending only the current exchange; regenerate a summary from all history on every turn; introduce a separate summary table or external summarizer.

Reasoning: this fits the current Chat summary field and PostgreSQL transaction model, makes retries idempotent, and avoids extra provider calls. Full message rows and semantic retrieval remain the detailed history source.

Consequences: the 4,000-character extractive summary is lossy. It cannot guarantee preservation of every fact; messages remain separately stored. Relevant files: `conversation_memory_service.py`, `models/chat.py`, `database.py`.

## 2026-11-03 - Token savings are shown only when measured

The chat token counter compares Clyptus.AI's estimated usage with a generic-chatbot baseline computed from the same question (full conversation, all retrieved passages, same instructions and answer). A request to always claim a saving against an unnamed model shown only by its last two characters was declined: users would see figures that were never measured. With no saving, the UI shows the token count positively without a savings claim. A named comparison model can be added if real measurements of that model exist.
# 2026-11-27 — Preserve behavior-specific patterns during cleanup

The audit called for shared helpers, but identical-looking code is not automatically equivalent. Message routes share a private entrypoint only after characterization tests established persistence and dispatch parity. Provider construction and shared greetings/technical patterns are centralized while provider ordering, vision restrictions, and stage-specific regex breadth remain local. Login handlers are only partially consolidated because lockout state, unlock-key consumption, and organisation eligibility have different public effects. Evaluation-only primary retry moved out of the live LLM service but remains deployment/evaluation-verified only.
